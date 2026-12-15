from flask import Flask, request, jsonify, render_template, redirect, url_for, send_from_directory, session, flash
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from flask_migrate import Migrate
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timezone, timedelta
import os
import re
import atexit
import threading
import secrets
import json
import sqlite3
import shutil
import subprocess
from dotenv import load_dotenv
from apscheduler.schedulers.background import BackgroundScheduler
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_CENTER
from reportlab.lib.units import cm

load_dotenv(interpolate=False)

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(app.instance_path, 'scheine.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

BACKUP_DIR = os.environ.get('BACKUP_DIR')
BACKUP_RETENTION_DAYS = 30

os.makedirs(app.instance_path, exist_ok=True)
secret_key_path = os.path.join(app.instance_path, 'secret_key.txt')
if os.environ.get('SECRET_KEY'):
    app.secret_key = os.environ['SECRET_KEY']
elif os.path.exists(secret_key_path):
    with open(secret_key_path) as f:
        app.secret_key = f.read().strip()
else:
    app.secret_key = secrets.token_hex(32)
    with open(secret_key_path, 'w') as f:
        f.write(app.secret_key)

# Login fuer /einstellungen. Ohne gesetzten Hash ist keine Anmeldung moeglich.
# Das Entwicklerpasswort "test" gilt nur im Debug- und Testbetrieb, nie am Kiosk
# (Gunicorn), damit niemand vor Ort mit dem Standardpasswort hineinkommt.
DEFAULT_ADMIN_PASSWORD_HASH = generate_password_hash('test')
ADMIN_PASSWORD_HASH = os.environ.get('ADMIN_PASSWORD_HASH') or None


def admin_passwort_hash():
    if ADMIN_PASSWORD_HASH:
        return ADMIN_PASSWORD_HASH
    if app.debug or app.testing:
        return DEFAULT_ADMIN_PASSWORD_HASH
    return None

db = SQLAlchemy(app)
migrate = Migrate(app, db)

# ===================== MODELLE =====================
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

# ===================== HILFSFUNKTIONEN =====================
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

# ===================== ROUTEN =====================

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/scheine')
def get_scheine():
    scheine = Arbeitsschein.query.all()
    return jsonify([{
        'id': s.id,
        'ae_nummer': s.ae_nummer,
        'vorgang': s.vorgang,
        'fach': s.fach,
        'firma': s.firma or '',
        'ort': s.ort or '',
        'personen': s.personen,
        'telefonnummer': s.telefonnummer or '',
        'status': s.status,
        'bemerkung': s.bemerkung or '',
        'ausgabedatum': als_utc_iso(s.ausgabedatum),
        'rueckgabedatum': als_utc_iso(s.rueckgabedatum),
        # Ab wann "seit ..." zählt: aktiv ab dem letzten In-Arbeit-Setzen,
        # unterbrochen ab der Unterbrechung.
        'seit': als_utc_iso((s.rueckgabedatum if s.status in INAKTIV else s.in_arbeit_seit)
                            or s.ausgabedatum)
    } for s in scheine])

@app.route('/eingabe', methods=['GET', 'POST'])
def eingabe():
    if request.method == 'POST':
        data = request.form
        raw_ae = (data.get('ae_nummer') or '').strip()

        def render_error(message):
            max_vorgaenge = get_max_vorgaenge()
            free_fach = get_next_fach()
            try:
                current_fach = get_fach_for_ae(normalize_ae(raw_ae))
            except ValueError:
                current_fach = None
            return render_template('eingabe.html', error=message,
                                   values=eingabe_form_values(),
                                   max_vorgaenge=max_vorgaenge, vorgang_options=get_vorgang_options(max_vorgaenge),
                                   next_fach=current_fach or free_fach,
                                   free_fach=free_fach,
                                   orte=Ort.query.order_by(func.lower(Ort.name).asc()).all(),
                                   firmen=Firma.query.order_by(func.lower(Firma.name).asc()).all())

        try:
            ae_nummer = normalize_ae(raw_ae)
            if not ae_nummer:
                raise ValueError("AE-Nummer darf nicht leer sein.")
            vorgang = parse_int(data.get('vorgang', 10), 'Vorgang', minimum=10, maximum=MAX_VORGANG)
            personen = parse_int(data.get('personen') or 0, 'Anzahl Mitarbeiter', minimum=0, maximum=MAX_PERSONEN)
            texts = text_fields(data)
        except ValueError as e:
            return render_error(str(e))

        with schein_lock:
            existing = Arbeitsschein.query.filter_by(ae_nummer=ae_nummer, vorgang=vorgang).first()
            if existing:
                # Doppelt abgeschickt (zweimal getippt): den eben angelegten Schein zeigen.
                if is_same_recent_schein(existing, personen, texts):
                    return redirect(url_for('index', neu=existing.id))
                return render_error("Diese AE-Nummer mit diesem Vorgang existiert bereits!")

            # Die Mappe bestimmt immer der Server. Weiterer Vorgang einer
            # vorhandenen AE: deren Mappe; neue AE: die kleinste freie.
            fach = get_fach_for_ae(ae_nummer) or get_next_fach()
            if fach is None:
                return render_error(mappen_voll_meldung())

            if texts['firma'] and not Firma.query.filter_by(name=texts['firma']).first():
                db.session.add(Firma(name=texts['firma']))
            if texts['ort'] and not Ort.query.filter_by(name=texts['ort']).first():
                db.session.add(Ort(name=texts['ort']))

            schein = Arbeitsschein(
                ae_nummer=ae_nummer,
                vorgang=vorgang,
                personen=personen,
                fach=fach,
                status='ausgegeben',
                **texts
            )
            db.session.add(schein)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                return render_error("Diese AE-Nummer mit diesem Vorgang existiert bereits!")

        # Startseite zeigt dann an, in welche Mappe der Schein gehört.
        return redirect(url_for('index', neu=schein.id))

    max_vorgaenge = get_max_vorgaenge()
    values = eingabe_form_values()
    try:
        values['ae_nummer'] = normalize_ae(values['ae_nummer'])
    except ValueError:
        values['ae_nummer'] = ''
    free_fach = get_next_fach()
    next_fach = get_fach_for_ae(values['ae_nummer']) or free_fach
    # Von der Startseite mit vorhandener AE: nächsten freien Vorgang vorschlagen.
    if values['ae_nummer'] and 'vorgang' not in request.args:
        values['vorgang'] = str(get_next_vorgang(values['ae_nummer']))
    orte = Ort.query.order_by(func.lower(Ort.name).asc()).all()
    firmen = Firma.query.order_by(func.lower(Firma.name).asc()).all()
    return render_template('eingabe.html', next_fach=next_fach, free_fach=free_fach, orte=orte, firmen=firmen,
                           error=None if next_fach else mappen_voll_meldung(),
                           values=values,
                           max_vorgaenge=max_vorgaenge, vorgang_options=get_vorgang_options(max_vorgaenge))

@app.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit(id):
    schein = Arbeitsschein.query.get_or_404(id)

    if request.method == 'POST':
        data = request.form

        def render_error(message):
            orte = Ort.query.order_by(func.lower(Ort.name).asc()).all()
            firmen = Firma.query.order_by(func.lower(Firma.name).asc()).all()
            max_vorgaenge = get_max_vorgaenge()
            return render_template('edit.html', schein=schein, orte=orte, firmen=firmen,
                                   max_vorgaenge=max_vorgaenge, vorgang_options=get_vorgang_options(max_vorgaenge),
                                   error=message, **edit_draft(schein, data))

        try:
            personen = parse_int(data.get('personen') or 0, 'Anzahl Mitarbeiter', minimum=0, maximum=MAX_PERSONEN)
            vorgang = parse_int(data.get('vorgang', schein.vorgang), 'Vorgang', minimum=10, maximum=MAX_VORGANG)
            texts = text_fields(data)
        except ValueError as e:
            return render_error(str(e))

        # Vor dem Ändern prüfen: sonst schreibt SQLAlchemy die Änderung bei der
        # nächsten Abfrage schon weg und es gibt einen Serverfehler statt Meldung.
        clash = Arbeitsschein.query.filter(
            Arbeitsschein.ae_nummer == schein.ae_nummer,
            Arbeitsschein.vorgang == vorgang,
            Arbeitsschein.id != schein.id,
        ).first()
        if clash:
            return render_error("Diese AE-Nummer mit diesem Vorgang existiert bereits!")

        with db.session.no_autoflush:
            if texts['firma'] and not Firma.query.filter_by(name=texts['firma']).first():
                db.session.add(Firma(name=texts['firma']))
            if texts['ort'] and not Ort.query.filter_by(name=texts['ort']).first():
                db.session.add(Ort(name=texts['ort']))
            schein.personen = personen
            schein.vorgang = vorgang
            for key, value in texts.items():
                setattr(schein, key, value)
            # Haken "Schein ist eingezogen": Schein liegt woanders, die Mappe
            # bleibt reserviert. Haken raus: wieder im Umlauf, er kommt zurück
            # in seine Mappe (unterbrochen), ein Scan setzt ihn dann in Arbeit.
            wechsel = None
            if 'eingezogen_form' in data:
                soll_eingezogen = bool(data.get('eingezogen'))
                if soll_eingezogen and schein.status != 'eingezogen':
                    status_setzen(schein, 'eingezogen')
                    wechsel = 'eingezogen'
                elif not soll_eingezogen and schein.status == 'eingezogen':
                    status_setzen(schein, 'zurueckgegeben')
                    wechsel = 'zurueck'

        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return render_error("Diese AE-Nummer mit diesem Vorgang existiert bereits!")

        # Startseite zeigt dann, was mit dem Schein in der Mappe passieren muss.
        return redirect(f'/?{wechsel}={schein.id}' if wechsel else '/')

    orte = Ort.query.order_by(func.lower(Ort.name).asc()).all()
    firmen = Firma.query.order_by(func.lower(Firma.name).asc()).all()
    max_vorgaenge = get_max_vorgaenge()
    return render_template('edit.html', schein=schein, orte=orte, firmen=firmen, max_vorgaenge=max_vorgaenge,
                           vorgang_options=get_vorgang_options(max_vorgaenge),
                           **edit_draft(schein, request.args))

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


@app.route('/status/<int:id>', methods=['PUT'])
def change_status(id):
    schein = Arbeitsschein.query.get_or_404(id)
    data = request.get_json(silent=True) or {}
    status = data.get('status')
    if status not in STATUS_VALUES:
        return jsonify({'error': 'Ungültiger Status'}), 400
    if not status_setzen(schein, status):
        # Doppelt gesendet (z. B. zweimal getippt): Zeiten nicht neu setzen.
        return jsonify({'message': 'Status unverändert'})
    db.session.commit()
    return jsonify({'message': 'Status geändert'})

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


@app.route('/delete/<int:id>', methods=['DELETE'])
def delete_schein(id):
    with schein_lock:
        schein = db.session.get(Arbeitsschein, id)
        if not schein:
            return jsonify({'error': 'Arbeitsschein nicht gefunden'}), 404
        token = secrets.token_urlsafe(12)
        db.session.add(Papierkorb(geloescht_am=utc_jetzt(), undo_token=token,
                                  ae_nummer=schein.ae_nummer, vorgang=schein.vorgang,
                                  fach=schein.fach, daten=schein_als_json(schein)))
        db.session.delete(schein)
        db.session.commit()
        papierkorb_aufraeumen()
    return jsonify({'message': 'Arbeitsschein erfolgreich gelöscht', 'undo': token})


@app.route('/restore/<token>', methods=['POST'])
def restore_schein(token):
    with schein_lock:
        eintrag = Papierkorb.query.filter_by(undo_token=token).first()
        if not eintrag or eintrag.geloescht_am < utc_jetzt() - timedelta(seconds=UNDO_SECONDS):
            return jsonify({'error': 'Rückgängig ist nicht mehr möglich.'}), 410
        schein, _, fehler = aus_papierkorb_holen(eintrag, neue_mappe_erlaubt=False)
        if fehler:
            return jsonify({'error': fehler[0]}), fehler[1]
    return jsonify({'message': 'Arbeitsschein wiederhergestellt', 'id': schein.id})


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


@app.route('/papierkorb/leeren', methods=['POST'])
def papierkorb_leeren():
    """Alle Einträge endgültig löschen. Nur angemeldet (Einstellungen)."""
    guard = require_login()
    if guard:
        return guard
    with schein_lock:
        anzahl = Papierkorb.query.delete()
        db.session.commit()
    return jsonify({'message': 'Papierkorb geleert', 'anzahl': anzahl})


# ===================== SCHICHTPLAN =====================
# Schichtplan KW Ingolstadt (Schichtplan_2026_-_A4.pdf): fester 28-Tage-Rhythmus,
# Tag 1 ist Montag, 12.01.2026. Je Tag die Schichten als (Beginn-Stunde, Gruppe).
# Mo-Sa: Frueh 06-14, Spaet 14-22, Nacht 22-06. Sonntag: 12 Stunden, 06-18 und 18-06.
# Gilt fuer den Kiosk offline und ohne Pflege, solange der Rhythmus gleich bleibt.
SCHICHT_ANKER = datetime(2026, 1, 12).date()
SCHICHT_GRUPPEN = {
    1: {'name': 'Schicht 1', 'farbe': 'Blau', 'hex': '#0476D9'},
    2: {'name': 'Schicht 2', 'farbe': 'Gelb', 'hex': '#FFC800'},
    3: {'name': 'Schicht 3', 'farbe': 'Rot', 'hex': '#E30613'},
    4: {'name': 'Schicht 4', 'farbe': 'Grün', 'hex': '#00A03C'},
}


def _woche(mo_di, mi_do, fr_sa, so):
    # Je Paar (Frueh, Spaet, Nacht), Sonntag (Tag, Nacht).
    werktag = lambda f, sp, n: [(6, f), (14, sp), (22, n)]
    return ([werktag(*mo_di)] * 2 + [werktag(*mi_do)] * 2 + [werktag(*fr_sa)] * 2
            + [[(6, so[0]), (18, so[1])]])


SCHICHT_RHYTHMUS = (
    _woche((2, 3, 4), (1, 2, 3), (4, 1, 2), (4, 2))
    + _woche((3, 4, 1), (2, 3, 4), (1, 2, 3), (1, 3))
    + _woche((4, 1, 2), (3, 4, 1), (2, 3, 4), (2, 4))
    + _woche((1, 2, 3), (4, 1, 2), (3, 4, 1), (3, 1))
)


def aktuelle_schicht(jetzt=None):
    """Welche Schichtgruppe gerade Dienst hat (Kiosk-Ortszeit)."""
    jetzt = jetzt or datetime.now()
    tag = jetzt.date()
    stunde = jetzt.hour
    if stunde < 6:
        # Vor 06:00 laeuft noch die Nachtschicht vom Vortag.
        tag -= timedelta(days=1)
        stunde += 24
    schichten = SCHICHT_RHYTHMUS[(tag - SCHICHT_ANKER).days % 28]
    gruppe = [g for beginn, g in schichten if beginn <= stunde][-1]
    return dict(SCHICHT_GRUPPEN[gruppe], gruppe=gruppe)


@app.route('/schicht')
def schicht():
    return jsonify(aktuelle_schicht())


def ort_sortierschluessel(ort):
    # Natuerlich sortieren (Block 2 vor Block 10), "Ohne Ort" ganz hinten.
    if not ort:
        return (1, [])
    teile = re.split(r'(\d+)', ort.casefold())
    return (0, [(0, int(t), '') if t.isdigit() else (1, 0, t) for t in teile if t])


def notfall_daten():
    """Alle Scheine, die gerade draussen sind, nach Ort gruppiert.
    Fuer den Notfall: wer arbeitet wo, wie viele Personen, welche Telefonnummer."""
    aktive = Arbeitsschein.query.filter(Arbeitsschein.status.in_(('ausgegeben', 'in arbeit'))).all()
    orte = {}
    for s in aktive:
        orte.setdefault((s.ort or '').strip(), []).append(s)
    gruppen = []
    for ort in sorted(orte, key=ort_sortierschluessel):
        scheine = sorted(orte[ort], key=lambda s: (str(s.ae_nummer), s.vorgang))
        gruppen.append({
            'ort': ort or 'Ohne Ort',
            'scheine': scheine,
            'personen': sum(s.personen or 0 for s in scheine),
        })
    return {
        'gruppen': gruppen,
        'scheine': len(aktive),
        'personen': sum(g['personen'] for g in gruppen),
    }


@app.route('/notfall')
def notfall():
    # Ohne Passwort: im Notfall zaehlt jede Sekunde.
    return render_template('notfall.html', notfall=notfall_daten(),
                           stand=datetime.now())


@app.route('/papierkorb')
def papierkorb_seite():
    # Ohne Passwort, erreichbar ueber den Knopf auf Anmeldeseite und Einstellungen.
    return render_template('papierkorb.html', papierkorb=papierkorb_liste(),
                           papierkorb_tage=PAPIERKORB_TAGE)


@app.route('/papierkorb/<int:id>/wiederherstellen', methods=['POST'])
def papierkorb_wiederherstellen(id):
    # Ohne Passwort, wie die Seite /papierkorb.
    with schein_lock:
        eintrag = db.session.get(Papierkorb, id)
        if not eintrag:
            return jsonify({'error': 'Eintrag nicht mehr im Papierkorb.'}), 404
        schein, hinweis, fehler = aus_papierkorb_holen(eintrag, neue_mappe_erlaubt=True)
        if fehler:
            return jsonify({'error': fehler[0]}), fehler[1]
    return jsonify({'message': 'Arbeitsschein wiederhergestellt', 'id': schein.id,
                    'ae_nummer': schein.ae_nummer, 'vorgang': schein.vorgang,
                    'fach': schein.fach, 'hinweis': hinweis})

@app.route('/einstellungen', methods=['GET', 'POST'])
def einstellungen():
    state = session_state()
    if state != 'ok':
        return redirect('/login?timeout=1' if state == 'timeout' else '/login')

    import_error = None

    if request.method == 'POST':
        data = request.form

        if 'max_mappen' in data:
            try:
                value = parse_int(data['max_mappen'], 'Maximale Anzahl Mappen', minimum=1, maximum=MAX_MAPPEN_LIMIT)
                upsert_setting('max_mappen', str(value))
                db.session.commit()
            except ValueError as e:
                import_error = str(e)

        if 'anzeige_form' in data:
            try:
                stufen = {name: parse_int(data.get(f'dauer_{name}_ab') or 0, f'{name.capitalize()} ab',
                                          minimum=0, maximum=MAX_DAUER_STUNDEN)
                          for name, _ in DAUER_STUFEN}
                upsert_setting('dauer_anzeigen', '1' if data.get('dauer_anzeigen') else '0')
                for name, wert in stufen.items():
                    upsert_setting(f'dauer_{name}_ab', str(wert))
                db.session.commit()
            except ValueError as e:
                import_error = str(e)

        if 'max_vorgaenge' in data:
            try:
                value = parse_int(data['max_vorgaenge'], 'Maximale Vorgänge', minimum=10, maximum=MAX_VORGAENGE_LIMIT)
                upsert_setting('max_vorgaenge', str(value))
                db.session.commit()
            except ValueError as e:
                import_error = str(e)

        # Datei-Import Orte
        if 'orte_file' in request.files:
            file = request.files['orte_file']
            if file and file.filename.lower().endswith('.txt'):
                try:
                    content = file.read().decode('utf-8')
                except UnicodeDecodeError:
                    import_error = "Die Orte-Datei konnte nicht gelesen werden (ungültige Zeichenkodierung, bitte als UTF-8 speichern)."
                else:
                    for line in content.splitlines():
                        name = line.strip()
                        if name and len(name) <= MAX_LEN['ort'] and not Ort.query.filter_by(name=name).first():
                            db.session.add(Ort(name=name))

        # Datei-Import Firmen
        if 'firmen_file' in request.files:
            file = request.files['firmen_file']
            if file and file.filename.lower().endswith('.txt'):
                try:
                    content = file.read().decode('utf-8')
                except UnicodeDecodeError:
                    import_error = "Die Firmen-Datei konnte nicht gelesen werden (ungültige Zeichenkodierung, bitte als UTF-8 speichern)."
                else:
                    for line in content.splitlines():
                        name = line.strip()
                        if name and len(name) <= MAX_LEN['firma'] and not Firma.query.filter_by(name=name).first():
                            db.session.add(Firma(name=name))

        db.session.commit()

    orte = Ort.query.order_by(func.lower(Ort.name).asc()).all()
    firmen = Firma.query.order_by(func.lower(Firma.name).asc()).all()

    return render_template('einstellungen.html',
                           max_mappen=get_max_mappen(),
                           max_vorgaenge=get_max_vorgaenge(),
                           orte=orte,
                           firmen=firmen,
                           papierkorb_anzahl=papierkorb_anzahl(),
                           papierkorb_tage=PAPIERKORB_TAGE,
                           backup=backup_status(),
                           dauer_anzeigen=get_dauer_anzeigen(),
                           dauer_stufen=get_dauer_stufen(),
                           error=import_error)

@app.route('/ort', methods=['POST'])
def add_ort():
    guard = require_login()
    if guard:
        return guard
    name = (request.get_json(silent=True) or {}).get('name', '').strip()
    if not name:
        return jsonify({'error': 'Name darf nicht leer sein'}), 400
    if len(name) > 100:
        return jsonify({'error': 'Name darf höchstens 100 Zeichen lang sein'}), 400
    existing = Ort.query.filter_by(name=name).first()
    if existing:
        return jsonify({'id': existing.id, 'name': existing.name})
    ort = Ort(name=name)
    db.session.add(ort)
    db.session.commit()
    return jsonify({'id': ort.id, 'name': ort.name})

@app.route('/ort/<int:id>', methods=['PUT'])
def update_ort(id):
    guard = require_login()
    if guard:
        return guard
    ort = Ort.query.get_or_404(id)
    name = (request.get_json(silent=True) or {}).get('name', '').strip()
    if not name:
        return jsonify({'error': 'Name darf nicht leer sein'}), 400
    if len(name) > 100:
        return jsonify({'error': 'Name darf höchstens 100 Zeichen lang sein'}), 400
    if Ort.query.filter(Ort.name == name, Ort.id != id).first():
        return jsonify({'error': 'Ort existiert bereits'}), 400
    ort.name = name
    db.session.commit()
    return jsonify({'message': 'Ort aktualisiert'})

@app.route('/ort/<int:id>', methods=['DELETE'])
def delete_ort(id):
    guard = require_login()
    if guard:
        return guard
    ort = Ort.query.get_or_404(id)
    db.session.delete(ort)
    db.session.commit()
    return jsonify({'message': 'Ort gelöscht'})

@app.route('/firma', methods=['POST'])
def add_firma():
    guard = require_login()
    if guard:
        return guard
    name = (request.get_json(silent=True) or {}).get('name', '').strip()
    if not name:
        return jsonify({'error': 'Name darf nicht leer sein'}), 400
    if len(name) > 100:
        return jsonify({'error': 'Name darf höchstens 100 Zeichen lang sein'}), 400
    existing = Firma.query.filter_by(name=name).first()
    if existing:
        return jsonify({'id': existing.id, 'name': existing.name})
    firma = Firma(name=name)
    db.session.add(firma)
    db.session.commit()
    return jsonify({'id': firma.id, 'name': firma.name})

@app.route('/firma/<int:id>', methods=['PUT'])
def update_firma(id):
    guard = require_login()
    if guard:
        return guard
    firma = Firma.query.get_or_404(id)
    name = (request.get_json(silent=True) or {}).get('name', '').strip()
    if not name:
        return jsonify({'error': 'Name darf nicht leer sein'}), 400
    if len(name) > 100:
        return jsonify({'error': 'Name darf höchstens 100 Zeichen lang sein'}), 400
    if Firma.query.filter(Firma.name == name, Firma.id != id).first():
        return jsonify({'error': 'Firma existiert bereits'}), 400
    firma.name = name
    db.session.commit()
    return jsonify({'message': 'Firma aktualisiert'})

@app.route('/firma/<int:id>', methods=['DELETE'])
def delete_firma(id):
    guard = require_login()
    if guard:
        return guard
    firma = Firma.query.get_or_404(id)
    db.session.delete(firma)
    db.session.commit()
    return jsonify({'message': 'Firma gelöscht'})

@app.route('/login', methods=['GET', 'POST'])
def login():
    kein_passwort = admin_passwort_hash() is None
    if request.method == 'POST':
        pw_hash = admin_passwort_hash()
        if pw_hash and check_password_hash(pw_hash, request.form.get('password', '')):
            session['logged_in'] = True
            session['last_activity'] = datetime.now(timezone.utc).isoformat()
            return redirect('/einstellungen')
        return render_template('login.html', error=None if kein_passwort else "Falsches Passwort",
                               kein_passwort=kein_passwort,
                               papierkorb_anzahl=papierkorb_anzahl(), version=version_info())
    return render_template('login.html', kein_passwort=kein_passwort,
                           papierkorb_anzahl=papierkorb_anzahl(), version=version_info())

@app.route('/logout')
def logout():
    session.clear()
    return redirect('/')

@app.route('/uebersicht')
def uebersicht():
    return render_template('uebersicht.html', now=datetime.now())

@app.route('/generate_pdf_now', methods=['POST'])
def generate_pdf_now():
    try:
        ssd = {}
        filename = generate_pdf(ssd)
    except Exception:
        app.logger.exception('PDF-Erzeugung fehlgeschlagen')
        return jsonify({'error': 'PDF konnte nicht erzeugt werden'}), 500
    return jsonify({'filename': filename, 'extern': ssd.get('extern'),
                    'extern_error': ssd.get('extern_error')})


def pdf_safe(value):
    text = '-' if value is None or value == '' else str(value)
    return (
        text.encode('latin-1', 'replace').decode('latin-1')
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
    )


# So viele Dateien bleiben immer liegen, auch wenn sie nach der Uhr alt sind.
# Der Kiosk hat kein Netz und damit keine Zeitsynchronisation: springt die Uhr
# (leere BIOS-Batterie, falsch gestellt), darf das nicht alle Backups löschen.
KEEP_NEWEST_FILES = BACKUP_RETENTION_DAYS


def cleanup_old_files(folder, prefix, suffix):
    """Löscht Dateien älter als BACKUP_RETENTION_DAYS, behält aber immer die neuesten."""
    if not folder or not os.path.isdir(folder):
        return
    cutoff = datetime.now() - timedelta(days=BACKUP_RETENTION_DAYS)
    # Dateinamen enthalten Datum/Uhrzeit, also sortiert der Name chronologisch.
    names = sorted(n for n in os.listdir(folder) if n.startswith(prefix) and n.endswith(suffix))
    for name in names[:-KEEP_NEWEST_FILES]:
        path = os.path.join(folder, name)
        try:
            if datetime.fromtimestamp(os.path.getmtime(path)) < cutoff:
                os.remove(path)
        except OSError:
            pass


def cleanup_old_pdfs(folder):
    cleanup_old_files(folder, 'uebersicht_', '.pdf')


PDF_CELL_MAX_CHARS = 600
pdf_lock = threading.Lock()


def generate_pdf(ssd_status=None):
    # Der Cron-Job läuft in einem eigenen Thread ohne Request-Kontext.
    # Lock: Knopf und 18-Uhr-Job sollen nicht gleichzeitig dieselbe Datei schreiben.
    with pdf_lock, app.app_context():
        scheine = (
            Arbeitsschein.query
            .order_by(Arbeitsschein.ae_nummer, Arbeitsschein.vorgang)
            .all()
        )
        filename = f"uebersicht_{datetime.now().strftime('%Y-%m-%d')}.pdf"
        filepath = os.path.join(app.static_folder, filename)
        # Erst in eine Zwischendatei, dann umbenennen: ein Abbruch hinterlässt
        # kein halbes PDF unter dem richtigen Namen.
        tmp_path = filepath + '.tmp'

        # Querformat, damit neun Spalten auf A4 passen. Hochformat mit den
        # alten Spaltenbreiten war breiter als die Seite und die Erzeugung
        # ist mit LayoutError abgebrochen.
        doc = SimpleDocTemplate(
            tmp_path,
            pagesize=landscape(A4),
            leftMargin=0.8 * cm,
            rightMargin=0.8 * cm,
            topMargin=1.0 * cm,
            bottomMargin=1.0 * cm,
            title='Arbeitsschein-Übersicht',
        )
        header_style = ParagraphStyle(
            'pdf-header',
            fontName='Helvetica-Bold',
            fontSize=8,
            leading=10,
            textColor=colors.white,
            alignment=TA_CENTER,
        )
        cell_style = ParagraphStyle(
            'pdf-cell',
            fontName='Helvetica',
            fontSize=8,
            leading=10,
            alignment=TA_LEFT,
        )
        title_style = ParagraphStyle(
            'pdf-title',
            fontName='Helvetica-Bold',
            fontSize=12,
            leading=14,
            textColor=colors.HexColor('#002d5a'),
            alignment=TA_LEFT,
        )

        headers = ["AE-Nummer", "Vorgang", "Mappe", "Firma", "Ort", "Mitarbeiter", "Telefon", "Status", "Bemerkung"]
        data = [[Paragraph(pdf_safe(h), header_style) for h in headers]]
        for s in scheine:
            status_de = {'zurueckgegeben': "Zurück", 'eingezogen': "Eingezogen"}.get(s.status, "In Arbeit")
            row = [
                s.ae_nummer,
                str(s.vorgang),
                str(s.fach),
                s.firma or "-",
                s.ort or "-",
                str(s.personen),
                s.telefonnummer or "-",
                status_de,
                s.bemerkung or "-",
            ]
            # Sehr lange Texte kürzen, eine Zeile höher als die Seite bricht das PDF ab.
            row = [v if len(v) <= PDF_CELL_MAX_CHARS else v[:PDF_CELL_MAX_CHARS] + ' …' for v in row]
            data.append([Paragraph(pdf_safe(value), cell_style) for value in row])

        col_widths = [2.6*cm, 1.8*cm, 1.6*cm, 4.4*cm, 3.4*cm, 2.4*cm, 3.2*cm, 2.6*cm, 5.7*cm]
        table = Table(data, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0078DC')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('GRID', (0, 0), (-1, -1), 0.4, colors.grey),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f3f8fd')]),
        ]))
        title = Paragraph(
            pdf_safe(f"Arbeitsscheine {datetime.now().strftime('%d.%m.%Y %H:%M')} - {len(scheine)} Einträge"),
            title_style,
        )
        try:
            doc.build([title, Spacer(1, 0.4 * cm), table])
            os.replace(tmp_path, filepath)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        cleanup_old_pdfs(app.static_folder)
        ergebnis = copy_pdf_to_backup_dir(filepath)
        if ssd_status is not None:
            ssd_status.update(ergebnis)
        return filename


def copy_pdf_to_backup_dir(filepath):
    """Legt das PDF zusätzlich auf die externe SSD. Fehler dort brechen den Export nicht ab.

    Gibt {'extern': True/False/None, 'extern_error': Text} zurück; None heißt,
    es ist keine Backup-SSD eingerichtet."""
    if not BACKUP_DIR:
        return {'extern': None, 'extern_error': None}
    if not os.path.isdir(BACKUP_DIR):
        app.logger.warning('PDF nicht auf SSD kopiert: %s nicht erreichbar', BACKUP_DIR)
        return {'extern': False, 'extern_error': 'Backup-SSD nicht erreichbar'}
    try:
        with sicherung_lock:
            alte_tmp_entfernen(BACKUP_DIR)
            auf_ssd_kopieren(filepath, os.path.join(BACKUP_DIR, os.path.basename(filepath)))
            cleanup_old_pdfs(BACKUP_DIR)
    except OSError as e:
        app.logger.exception('PDF konnte nicht auf die SSD kopiert werden')
        return {'extern': False, 'extern_error': str(e)}
    return {'extern': True, 'extern_error': None}


def run_scheduled(job):
    try:
        job()
    except Exception:
        app.logger.exception('Geplanter Job %s ist fehlgeschlagen', getattr(job, '__name__', job))

# ===================== BACKUP =====================
def get_db_path():
    uri = app.config['SQLALCHEMY_DATABASE_URI']
    prefix = 'sqlite:///'
    return uri[len(prefix):] if uri.startswith(prefix) else None

def datenbank_ok(pfad):
    """True, wenn die Datei eine vollständige, unbeschädigte SQLite-Datenbank ist."""
    try:
        con = sqlite3.connect(f'file:{pfad}?mode=ro', uri=True)
        try:
            return con.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        finally:
            con.close()
    except sqlite3.Error:
        return False


def _tmp_entfernen(pfad):
    try:
        os.remove(pfad)
    except OSError:
        pass


def auf_ssd_kopieren(quelle, ziel):
    """Kopiert auf die Backup-SSD. Erst in eine .tmp-Datei, die geprüft wird
    (Größe, bei Datenbanken die SQLite-Integrität); nur dann bekommt sie den
    endgültigen Namen. Wird die SSD beim Kopieren abgezogen, bleibt höchstens
    eine .tmp-Datei liegen, nie ein halbes Backup mit gültigem Namen.
    Zeitstempel und Rechte werden mitgenommen, wenn das Dateisystem es
    erlaubt: exFAT (für Windows lesbar) lehnt chmod ab."""
    tmp = ziel + '.tmp'
    try:
        shutil.copyfile(quelle, tmp)
        with open(tmp, 'rb') as f:
            os.fsync(f.fileno())
        if os.path.getsize(tmp) != os.path.getsize(quelle):
            raise OSError(f'Kopie auf der SSD unvollständig: {os.path.basename(ziel)}')
        if ziel.endswith('.db') and not datenbank_ok(tmp):
            raise OSError(f'Kopie auf der SSD beschädigt: {os.path.basename(ziel)}')
        try:
            shutil.copystat(quelle, tmp)
        except OSError:
            try:
                st = os.stat(quelle)
                os.utime(tmp, (st.st_atime, st.st_mtime))
            except OSError:
                pass
        os.replace(tmp, ziel)
    except OSError:
        _tmp_entfernen(tmp)
        raise


# Backup und PDF-Kopie schreiben in dieselben Ordner. Das Schloss sorgt dafür,
# dass immer nur einer kopiert oder aufräumt (z. B. PDF-Knopf während des
# nächtlichen Backups), sonst könnte das Aufräumen eine laufende Kopie löschen.
sicherung_lock = threading.Lock()
TMP_MAX_ALTER_SEKUNDEN = 3600


def alte_tmp_entfernen(ordner):
    """Reste abgebrochener Kopien (*.tmp) wegräumen, nur solche, die älter
    als eine Stunde sind: eine gerade laufende Kopie bleibt in jedem Fall stehen."""
    try:
        namen = os.listdir(ordner)
    except OSError:
        return
    grenze = datetime.now().timestamp() - TMP_MAX_ALTER_SEKUNDEN
    for name in namen:
        if name.endswith('.tmp') and (name.startswith('scheine_') or name.startswith('uebersicht_')):
            pfad = os.path.join(ordner, name)
            try:
                if os.path.getmtime(pfad) < grenze:
                    _tmp_entfernen(pfad)
            except OSError:
                pass


def cleanup_old_backups(directory):
    cleanup_old_files(directory, 'scheine_', '.db')


def latest_backup_age_hours():
    """Alter des neuesten lokalen Backups in Stunden, None wenn es keins gibt."""
    db_path = get_db_path()
    if not db_path:
        return None
    backup_dir = os.path.join(os.path.dirname(db_path), 'backups')
    if not os.path.isdir(backup_dir):
        return None
    times = [os.path.getmtime(os.path.join(backup_dir, n)) for n in os.listdir(backup_dir)
             if n.startswith('scheine_') and n.endswith('.db')]
    if not times:
        return None
    return (datetime.now().timestamp() - max(times)) / 3600


def neueste_backup_datei(verzeichnis):
    """(Dateiname, Zeit) des neuesten Backups im Verzeichnis oder None."""
    try:
        namen = [n for n in os.listdir(verzeichnis) if n.startswith('scheine_') and n.endswith('.db')]
    except OSError:
        return None
    if not namen:
        return None
    pfade = [os.path.join(verzeichnis, n) for n in namen]
    neuester = max(pfade, key=os.path.getmtime)
    return os.path.basename(neuester), datetime.fromtimestamp(os.path.getmtime(neuester))


def speicher_info(verzeichnis):
    try:
        u = shutil.disk_usage(verzeichnis)
    except OSError:
        return None
    return {'frei_gb': round(u.free / 1e9, 1), 'frei_prozent': round(u.free * 100 / u.total)}


# Version für die Einstellungen, aus dem Git-Stand des Kiosks: Versionsnummer
# = Anzahl Commits (1.<n>), dazu Kurz-Hash, Datum des Stands und wann das
# Gerät zuletzt aktualisiert wurde (letzte Änderung von HEAD, z. B. git pull).
# Einmal beim ersten Aufruf ermittelt, nach einem Update startet die App neu.
_version_cache = None


def version_info():
    global _version_cache
    if _version_cache is not None:
        return _version_cache
    repo = os.path.dirname(os.path.abspath(__file__))

    def git(*args):
        try:
            out = subprocess.run(['git', '-c', 'safe.directory=*', '-C', repo] + list(args),
                                 capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    info = {'version': None, 'commit': None, 'stand': None, 'aktualisiert': None}
    anzahl = git('rev-list', '--count', 'HEAD')
    if anzahl and anzahl.isdigit():
        info['version'] = f'1.{anzahl}'
    log = git('log', '-1', '--format=%h %ct')
    if log and ' ' in log:
        commit, zeit = log.split(' ', 1)
        info['commit'] = commit
        if zeit.isdigit():
            info['stand'] = datetime.fromtimestamp(int(zeit)).strftime('%d.%m.%Y')
    try:
        with open(os.path.join(repo, '.git', 'logs', 'HEAD'), encoding='utf-8', errors='replace') as f:
            letzte = f.read().strip().splitlines()[-1]
        zeit = letzte.split('>', 1)[1].split()[0]
        info['aktualisiert'] = datetime.fromtimestamp(int(zeit)).strftime('%d.%m.%Y')
    except (OSError, IndexError, ValueError):
        info['aktualisiert'] = info['stand']
    _version_cache = info
    return info


def alter_text(dauer):
    """Wie lange her, lesbar: gerade eben, vor 5 Min., vor 3 Std., vor 2 Tagen."""
    minuten = max(0, int(dauer.total_seconds() // 60))
    if minuten < 1:
        return 'gerade eben'
    if minuten < 60:
        return f'vor {minuten} Min.'
    stunden = minuten // 60
    if stunden < 24:
        return f'vor {stunden} Std.'
    tage = stunden // 24
    return 'vor 1 Tag' if tage == 1 else f'vor {tage} Tagen'


def backup_status():
    """Zustand der Backups für die Einstellungen (lokal, Backup-SSD, Speicher)."""
    jetzt = datetime.now()
    status = {'lokal': None, 'extern': None, 'extern_konfiguriert': bool(BACKUP_DIR),
              'extern_erreichbar': None, 'speicher': None, 'speicher_extern': None, 'warnungen': []}
    db_path = get_db_path()
    if db_path:
        lokal_dir = os.path.join(os.path.dirname(db_path), 'backups')
        status['speicher'] = speicher_info(os.path.dirname(db_path))
        neu = neueste_backup_datei(lokal_dir)
        if neu:
            status['lokal'] = {'zeit': neu[1].strftime('%d.%m.%Y %H:%M'),
                               'stunden': round((jetzt - neu[1]).total_seconds() / 3600, 1),
                               'alter': alter_text(jetzt - neu[1])}
    if BACKUP_DIR:
        status['extern_erreichbar'] = os.path.isdir(BACKUP_DIR)
        if status['extern_erreichbar']:
            status['speicher_extern'] = speicher_info(BACKUP_DIR)
            neu = neueste_backup_datei(BACKUP_DIR)
            if neu:
                status['extern'] = {'zeit': neu[1].strftime('%d.%m.%Y %H:%M'),
                                    'stunden': round((jetzt - neu[1]).total_seconds() / 3600, 1),
                                    'alter': alter_text(jetzt - neu[1])}

    w = status['warnungen']
    if not status['lokal']:
        w.append('Es gibt noch kein Backup.')
    elif status['lokal']['stunden'] > 26:
        w.append('Das letzte Backup ist älter als einen Tag.')
    if BACKUP_DIR and not status['extern_erreichbar']:
        w.append('Die Backup-SSD ist nicht erreichbar.')
    elif BACKUP_DIR and (not status['extern'] or status['extern']['stunden'] > 26):
        w.append('Auf der Backup-SSD liegt kein aktuelles Backup.')
    for name, info in (('Systemplatte', status['speicher']), ('Backup-SSD', status['speicher_extern'])):
        if info and (info['frei_prozent'] < 10 or info['frei_gb'] < 1):
            w.append(f'Auf der {name} ist kaum noch Platz frei.')
    return status


def backup_if_overdue():
    """Beim Start: Backup nachholen, wenn das letzte älter als ein Tag ist (Gerät war um 3 Uhr aus)."""
    with app.app_context():
        age = latest_backup_age_hours()
        if age is None or age > 24:
            backup_database()

def backup_database():
    # Nie zwei Backups oder Backup und PDF-Kopie gleichzeitig (Knopf und Nachtlauf).
    with sicherung_lock:
        return _backup_database()


def _backup_database():
    db_path = get_db_path()
    if not db_path or not os.path.exists(db_path):
        return {'local': None, 'external': False, 'external_error': None}

    backup_dir = os.path.join(os.path.dirname(db_path), 'backups')
    os.makedirs(backup_dir, exist_ok=True)
    filename = f"scheine_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.db"
    local_path = os.path.join(backup_dir, filename)

    # Erst als .tmp schreiben und prüfen, dann umbenennen: ein Absturz mitten
    # im Backup hinterlässt so nie eine halbe Datei mit gültigem Namen.
    alte_tmp_entfernen(backup_dir)
    tmp_path = local_path + '.tmp'
    source = sqlite3.connect(db_path)
    dest = sqlite3.connect(tmp_path)
    with dest:
        source.backup(dest)
    source.close()
    dest.close()
    if not datenbank_ok(tmp_path):
        _tmp_entfernen(tmp_path)
        raise RuntimeError('Backup fehlgeschlagen: Kopie der Datenbank ist beschädigt')
    os.replace(tmp_path, local_path)
    cleanup_old_backups(backup_dir)

    external_ok = False
    external_error = None
    if BACKUP_DIR:
        if os.path.isdir(BACKUP_DIR):
            try:
                alte_tmp_entfernen(BACKUP_DIR)
                auf_ssd_kopieren(local_path, os.path.join(BACKUP_DIR, filename))
                cleanup_old_backups(BACKUP_DIR)
                external_ok = True
            except OSError as e:
                external_error = str(e)
        else:
            external_error = f"Backup-Verzeichnis {BACKUP_DIR} nicht erreichbar"

    return {'local': local_path, 'external': external_ok, 'external_error': external_error}

@app.route('/backup_now', methods=['POST'])
def backup_now():
    guard = require_login()
    if guard:
        return guard
    try:
        result = backup_database()
    except (RuntimeError, sqlite3.Error, OSError) as e:
        app.logger.exception('Backup fehlgeschlagen')
        return jsonify({'error': str(e) if isinstance(e, RuntimeError) else 'Backup fehlgeschlagen'}), 500
    if not result['local']:
        return jsonify({'error': 'Backup fehlgeschlagen: Datenbank nicht gefunden'}), 500
    return jsonify({
        'message': 'Backup erstellt',
        'external': result['external'],
        'external_error': result['external_error']
    })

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


with app.app_context():
    db.create_all()
    spalten_nachruesten()
    autoincrement_nachruesten()

# ===================== SCHEDULER =====================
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

# ===================== START =====================
if __name__ == '__main__':
    # Ohne Reloader, sonst importiert Flask das Modul zweimal (zwei Scheduler).
    app.run(debug=True, use_reloader=False)