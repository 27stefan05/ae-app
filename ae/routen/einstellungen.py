"""Anmeldung, Einstellungen, Orte und Firmen pflegen, Backup auf Knopfdruck."""

from flask import request, jsonify, render_template, redirect, session
from sqlalchemy import func
from werkzeug.security import check_password_hash
from datetime import datetime, timezone
import sqlite3

from ae.core import app, db, admin_passwort_hash
from ae.models import Ort, Firma
from ae.hilfen import (
    session_state, parse_int, MAX_MAPPEN_LIMIT, upsert_setting, MAX_DAUER_STUNDEN,
    DAUER_STUFEN, MAX_VORGAENGE_LIMIT, MAX_LEN, get_max_mappen, get_max_vorgaenge,
    get_dauer_anzeigen, get_dauer_stufen, require_login,
)
from ae.papierkorb import papierkorb_anzahl, PAPIERKORB_TAGE
from ae.version import version_info
from ae.backup import backup_status, backup_database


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
