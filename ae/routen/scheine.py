"""Seiten und Aktionen rund um Arbeitsscheine: Start, Anlegen, Bearbeiten, Status, Löschen."""

from flask import request, jsonify, render_template, redirect, url_for
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from datetime import timedelta
import secrets

from ae import papierkorb
from ae.core import app, db
from ae.models import Arbeitsschein, Ort, Firma, Papierkorb
from ae.hilfen import (
    als_utc_iso, INAKTIV, get_max_vorgaenge, get_next_fach, get_fach_for_ae, normalize_ae,
    eingabe_form_values, get_vorgang_options, parse_int, MAX_VORGANG, MAX_PERSONEN,
    text_fields, schein_lock, is_same_recent_schein, mappen_voll_meldung, get_next_vorgang,
    edit_draft, status_setzen, STATUS_VALUES,
)
from ae.papierkorb import utc_jetzt, schein_als_json, papierkorb_aufraeumen, aus_papierkorb_holen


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
        if not eintrag or eintrag.geloescht_am < utc_jetzt() - timedelta(seconds=papierkorb.UNDO_SECONDS):
            return jsonify({'error': 'Rückgängig ist nicht mehr möglich.'}), 410
        schein, _, fehler = aus_papierkorb_holen(eintrag, neue_mappe_erlaubt=False)
        if fehler:
            return jsonify({'error': fehler[0]}), fehler[1]
    return jsonify({'message': 'Arbeitsschein wiederhergestellt', 'id': schein.id})
