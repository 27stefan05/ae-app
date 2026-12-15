"""Papierkorb-Seite, Wiederherstellen und Leeren."""

from flask import jsonify, render_template

from ae.core import app, db
from ae.models import Papierkorb
from ae.hilfen import require_login, schein_lock
from ae.papierkorb import papierkorb_liste, PAPIERKORB_TAGE, aus_papierkorb_holen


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
