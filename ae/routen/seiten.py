"""Übersicht, Notfallliste, Schichtgruppe und PDF auf Knopfdruck."""

from flask import jsonify, render_template
from datetime import datetime

from ae.core import app
from ae.schichtplan import aktuelle_schicht
from ae.notfall import notfall_daten
from ae.pdf import generate_pdf


@app.route('/schicht')
def schicht():
    return jsonify(aktuelle_schicht())


@app.route('/notfall')
def notfall():
    # Ohne Passwort: im Notfall zaehlt jede Sekunde.
    return render_template('notfall.html', notfall=notfall_daten(),
                           stand=datetime.now())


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
